import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  fetchAdminAuditLogs,
  fetchAdminUsers,
  fetchAuditLogs,
  triggerAdminPurgeExpired,
} from '../api/client';

function isAuthError(err) {
  return (
    err instanceof ApiError &&
    (err.status === 401 || err.code === 'AUTH_REQUIRED')
  );
}

function formatTimestamp(isoString) {
  if (!isoString) return '—';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return String(isoString);
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function truncateSessionId(sessionId) {
  if (!sessionId) return '—';
  const str = String(sessionId);
  if (str.length <= 12) return str;
  return `${str.slice(0, 8)}…`;
}

function getStatusVariant(status) {
  const normalized = String(status || '').toLowerCase();
  if (
    normalized === 'ok' ||
    normalized === 'success' ||
    normalized === 'succeeded' ||
    normalized === 'completed'
  ) {
    return 'ok';
  }
  if (
    normalized.includes('denied') ||
    normalized.includes('fail') ||
    normalized.includes('error') ||
    normalized.includes('reject')
  ) {
    return 'error';
  }
  return 'warn';
}

export default function AuditLogPanel({
  isOpen,
  onClose,
  authToken,
  currentUser,
  onAuthExpired,
}) {
  const isAuthenticated = Boolean(authToken || currentUser);
  const isAdmin = currentUser?.role === 'admin';
  const [activeTab, setActiveTab] = useState('my');

  // My Activity state
  const [myLogs, setMyLogs] = useState([]);
  const [isLoadingMy, setIsLoadingMy] = useState(false);
  const [myError, setMyError] = useState('');
  const [mySearch, setMySearch] = useState('');
  const [myActionFilter, setMyActionFilter] = useState('all');

  // Admin state
  const [adminLogs, setAdminLogs] = useState([]);
  const [adminUsers, setAdminUsers] = useState([]);
  const [isLoadingAdmin, setIsLoadingAdmin] = useState(false);
  const [adminError, setAdminError] = useState('');
  const [adminSearch, setAdminSearch] = useState('');
  const [adminActionFilter, setAdminActionFilter] = useState('all');
  const [isPurging, setIsPurging] = useState(false);
  const [purgeMessage, setPurgeMessage] = useState('');
  const [purgeError, setPurgeError] = useState('');

  const purgeInFlightRef = useRef(false);

  const loadMyLogs = useCallback(async () => {
    if (!isAuthenticated) return;
    setIsLoadingMy(true);
    setMyError('');
    try {
      const data = await fetchAuditLogs(authToken);
      setMyLogs(Array.isArray(data?.logs) ? data.logs : []);
    } catch (err) {
      if (isAuthError(err)) {
        onClose?.();
        onAuthExpired?.(err.message);
      } else {
        setMyError(
          err instanceof ApiError
            ? err.message
            : 'Unable to load your activity logs.'
        );
      }
    } finally {
      setIsLoadingMy(false);
    }
  }, [isAuthenticated, authToken, onAuthExpired, onClose]);

  const loadAdminData = useCallback(async () => {
    if (!isAuthenticated || !isAdmin) return;
    setIsLoadingAdmin(true);
    setAdminError('');
    try {
      const [logsRes, usersRes] = await Promise.all([
        fetchAdminAuditLogs(authToken, 100),
        fetchAdminUsers(authToken),
      ]);
      setAdminLogs(Array.isArray(logsRes?.logs) ? logsRes.logs : []);
      setAdminUsers(Array.isArray(usersRes?.users) ? usersRes.users : []);
    } catch (err) {
      if (isAuthError(err)) {
        onClose?.();
        onAuthExpired?.(err.message);
      } else {
        setAdminError(
          err instanceof ApiError
            ? err.message
            : 'Unable to load admin audit logs and users.'
        );
      }
    } finally {
      setIsLoadingAdmin(false);
    }
  }, [isAuthenticated, authToken, isAdmin, onAuthExpired, onClose]);

  useEffect(() => {
    if (!isOpen) return;
    setPurgeMessage('');
    setPurgeError('');
    if (!isAdmin && activeTab === 'admin') {
      setActiveTab('my');
    }
  }, [isOpen, isAdmin, activeTab]);

  useEffect(() => {
    if (!isOpen || !isAuthenticated) return;
    if (activeTab === 'my') {
      loadMyLogs();
    } else if (activeTab === 'admin' && isAdmin) {
      loadAdminData();
    }
  }, [isOpen, isAuthenticated, activeTab, isAdmin, loadMyLogs, loadAdminData]);

  useEffect(() => {
    if (!isOpen) return undefined;
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        onClose?.();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen, onClose]);

  const handlePurgeExpired = async () => {
    if (!isAuthenticated || !isAdmin || purgeInFlightRef.current) return;
    purgeInFlightRef.current = true;
    setIsPurging(true);
    setPurgeMessage('');
    setPurgeError('');

    try {
      const result = await triggerAdminPurgeExpired(authToken);
      const count = Number(result?.purged_sessions ?? 0);
      setPurgeMessage(
        count === 1
          ? 'Purged 1 expired session.'
          : `Purged ${count} expired sessions.`
      );
      await loadAdminData();
    } catch (err) {
      if (isAuthError(err)) {
        onClose?.();
        onAuthExpired?.(err.message);
      } else {
        setPurgeError(
          err instanceof ApiError
            ? err.message
            : 'Unable to purge expired sessions.'
        );
      }
    } finally {
      setIsPurging(false);
      purgeInFlightRef.current = false;
    }
  };

  const myUniqueActions = useMemo(() => {
    const actions = new Set();
    myLogs.forEach((log) => {
      if (log?.action) actions.add(log.action);
    });
    return Array.from(actions).slice(0, 8);
  }, [myLogs]);

  const filteredMyLogs = useMemo(() => {
    const q = mySearch.trim().toLowerCase();
    return myLogs.filter((log) => {
      if (myActionFilter !== 'all' && log?.action !== myActionFilter) {
        return false;
      }
      if (!q) return true;
      const haystack = [
        log?.action,
        log?.status,
        log?.session_id,
        log?.detail,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [myLogs, mySearch, myActionFilter]);

  const adminUniqueActions = useMemo(() => {
    const actions = new Set();
    adminLogs.forEach((log) => {
      if (log?.action) actions.add(log.action);
    });
    return Array.from(actions).slice(0, 8);
  }, [adminLogs]);

  const filteredAdminLogs = useMemo(() => {
    const q = adminSearch.trim().toLowerCase();
    return adminLogs.filter((log) => {
      if (adminActionFilter !== 'all' && log?.action !== adminActionFilter) {
        return false;
      }
      if (!q) return true;
      const haystack = [
        log?.username,
        log?.action,
        log?.status,
        log?.session_id,
        log?.detail,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [adminLogs, adminSearch, adminActionFilter]);

  if (!isOpen) return null;

  const isRefreshing = activeTab === 'my' ? isLoadingMy : isLoadingAdmin;
  const handleRefresh = () => {
    if (activeTab === 'my') {
      loadMyLogs();
    } else {
      loadAdminData();
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose?.();
        }
      }}
    >
      <div
        className="audit-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="audit-modal-title"
      >
        <div className="audit-modal-header">
          <div className="audit-modal-title-group">
            <h2 id="audit-modal-title">Activity &amp; Audit Logs</h2>
            <p className="audit-modal-subtitle">
              Signed in as <strong>{currentUser?.username || 'user'}</strong>
              {isAdmin && (
                <span className="admin-role-pill audit-inline-pill">Admin</span>
              )}
            </p>
          </div>
          <div className="audit-modal-header-actions">
            <button
              type="button"
              className="btn btn--secondary btn--sm btn--refresh"
              onClick={handleRefresh}
              disabled={isRefreshing || isPurging}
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
                className={isRefreshing ? 'icon-spin' : ''}
                aria-hidden="true"
              >
                <path d="M21 12a9 9 0 1 1-2.64-6.36" />
                <polyline points="21 3 21 9 15 9" />
              </svg>
              <span>{isRefreshing ? 'Refreshing...' : 'Refresh'}</span>
            </button>
            <button
              type="button"
              className="btn btn--secondary btn--sm audit-close-btn"
              onClick={onClose}
              aria-label="Close activity panel"
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
              <span className="audit-close-label">Close</span>
            </button>
          </div>
        </div>

        {isAdmin && (
          <div
            className="sidebar-tabs audit-tabs"
            role="tablist"
            aria-label="Activity sections"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'my'}
              className={`sidebar-tab ${
                activeTab === 'my' ? 'sidebar-tab--active' : ''
              }`}
              onClick={() => setActiveTab('my')}
            >
              My Activity
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === 'admin'}
              className={`sidebar-tab ${
                activeTab === 'admin' ? 'sidebar-tab--active' : ''
              }`}
              onClick={() => setActiveTab('admin')}
            >
              Admin
            </button>
          </div>
        )}

        <div className="audit-modal-body">
          {activeTab === 'my' ? (
            <div className="audit-section">
              <div className="audit-toolbar">
                <div className="search-input-wrap audit-search-wrap">
                  <svg
                    width="15"
                    height="15"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className="search-icon"
                    aria-hidden="true"
                  >
                    <circle cx="11" cy="11" r="8" />
                    <line x1="21" y1="21" x2="16.65" y2="16.65" />
                  </svg>
                  <input
                    type="text"
                    className="form-control search-control"
                    value={mySearch}
                    onChange={(e) => setMySearch(e.target.value)}
                    placeholder="Filter by action, status, session, or detail..."
                    aria-label="Filter your activity logs"
                  />
                  {mySearch && (
                    <button
                      type="button"
                      className="search-clear-btn"
                      onClick={() => setMySearch('')}
                      aria-label="Clear filter"
                    >
                      ×
                    </button>
                  )}
                </div>

                {myUniqueActions.length > 0 && (
                  <div className="filter-pills" role="group" aria-label="Filter by action">
                    <button
                      type="button"
                      className={`filter-pill ${
                        myActionFilter === 'all' ? 'filter-pill--active' : ''
                      }`}
                      onClick={() => setMyActionFilter('all')}
                    >
                      All ({myLogs.length})
                    </button>
                    {myUniqueActions.map((action) => (
                      <button
                        key={action}
                        type="button"
                        className={`filter-pill ${
                          myActionFilter === action ? 'filter-pill--active' : ''
                        }`}
                        onClick={() => setMyActionFilter(action)}
                      >
                        {action}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {myError && (
                <div className="alert alert--error audit-alert" role="alert">
                  {myError}
                </div>
              )}

              {isLoadingMy && myLogs.length === 0 ? (
                <p className="cleaning-muted">Loading activity logs...</p>
              ) : filteredMyLogs.length === 0 ? (
                <div className="empty-state-box">
                  <p className="cleaning-muted">
                    {myLogs.length === 0
                      ? 'No activity recorded yet.'
                      : 'No activity entries match your current filter.'}
                  </p>
                  {(mySearch || myActionFilter !== 'all') && (
                    <button
                      type="button"
                      className="btn btn--secondary btn--sm"
                      onClick={() => {
                        setMySearch('');
                        setMyActionFilter('all');
                      }}
                    >
                      Clear filters
                    </button>
                  )}
                </div>
              ) : (
                <div className="audit-table-wrap">
                  <table className="audit-table">
                    <thead>
                      <tr>
                        <th>Action</th>
                        <th>Status</th>
                        <th>Session</th>
                        <th>Detail</th>
                        <th>Time</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredMyLogs.map((log) => {
                        const variant = getStatusVariant(log.status);
                        return (
                          <tr key={log.id}>
                            <td>
                              <span className="audit-action-code">
                                {log.action || '—'}
                              </span>
                            </td>
                            <td>
                              <span
                                className={`audit-status-badge audit-status-badge--${variant}`}
                              >
                                {log.status || 'unknown'}
                              </span>
                            </td>
                            <td>
                              <span
                                className="audit-session-code"
                                title={log.session_id || ''}
                              >
                                {truncateSessionId(log.session_id)}
                              </span>
                            </td>
                            <td className="audit-detail-cell">
                              {log.detail || '—'}
                            </td>
                            <td className="audit-time-cell tabular-nums">
                              {formatTimestamp(log.created_at)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ) : (
            <div className="audit-admin-stack">
              {adminError && (
                <div className="alert alert--error audit-alert" role="alert">
                  {adminError}
                </div>
              )}

              <section className="audit-admin-card" aria-label="Registered users">
                <div className="audit-admin-card-header">
                  <div className="panel-title-with-icon">
                    <h3>Registered Users</h3>
                    <span className="count-pill">{adminUsers.length}</span>
                  </div>
                  <button
                    type="button"
                    className="btn btn--danger btn--sm"
                    onClick={handlePurgeExpired}
                    disabled={isPurging || isLoadingAdmin}
                  >
                    {isPurging ? 'Purging...' : 'Purge Expired Sessions'}
                  </button>
                </div>

                {purgeMessage && (
                  <div className="alert alert--success audit-alert" role="status">
                    {purgeMessage}
                  </div>
                )}

                {purgeError && (
                  <div className="alert alert--error audit-alert" role="alert">
                    {purgeError}
                  </div>
                )}

                {isLoadingAdmin && adminUsers.length === 0 ? (
                  <p className="cleaning-muted">Loading users...</p>
                ) : adminUsers.length === 0 ? (
                  <p className="cleaning-muted">No users found.</p>
                ) : (
                  <div className="audit-table-wrap">
                    <table className="audit-table">
                      <thead>
                        <tr>
                          <th>Username</th>
                          <th>Role</th>
                          <th>Sessions</th>
                          <th>Created</th>
                        </tr>
                      </thead>
                      <tbody>
                        {adminUsers.map((user) => (
                          <tr key={user.id}>
                            <td>
                              <strong>{user.username}</strong>
                            </td>
                            <td>
                              <span
                                className={`badge ${
                                  user.role === 'admin'
                                    ? 'admin-role-pill'
                                    : 'badge--original'
                                }`}
                              >
                                {user.role || 'user'}
                              </span>
                            </td>
                            <td className="tabular-nums">
                              {Number(user.session_count ?? 0).toLocaleString()}
                            </td>
                            <td className="audit-time-cell tabular-nums">
                              {formatTimestamp(user.created_at)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <section
                className="audit-admin-card"
                aria-label="System-wide audit logs"
              >
                <div className="audit-admin-card-header">
                  <div className="panel-title-with-icon">
                    <h3>System-Wide Audit Logs</h3>
                    <span className="count-pill">{adminLogs.length}</span>
                  </div>
                </div>

                <div className="audit-toolbar">
                  <div className="search-input-wrap audit-search-wrap">
                    <svg
                      width="15"
                      height="15"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      className="search-icon"
                      aria-hidden="true"
                    >
                      <circle cx="11" cy="11" r="8" />
                      <line x1="21" y1="21" x2="16.65" y2="16.65" />
                    </svg>
                    <input
                      type="text"
                      className="form-control search-control"
                      value={adminSearch}
                      onChange={(e) => setAdminSearch(e.target.value)}
                      placeholder="Filter by user, action, status, session, or detail..."
                      aria-label="Filter system-wide audit logs"
                    />
                    {adminSearch && (
                      <button
                        type="button"
                        className="search-clear-btn"
                        onClick={() => setAdminSearch('')}
                        aria-label="Clear filter"
                      >
                        ×
                      </button>
                    )}
                  </div>

                  {adminUniqueActions.length > 0 && (
                    <div
                      className="filter-pills"
                      role="group"
                      aria-label="Filter system logs by action"
                    >
                      <button
                        type="button"
                        className={`filter-pill ${
                          adminActionFilter === 'all' ? 'filter-pill--active' : ''
                        }`}
                        onClick={() => setAdminActionFilter('all')}
                      >
                        All ({adminLogs.length})
                      </button>
                      {adminUniqueActions.map((action) => (
                        <button
                          key={action}
                          type="button"
                          className={`filter-pill ${
                            adminActionFilter === action
                              ? 'filter-pill--active'
                              : ''
                          }`}
                          onClick={() => setAdminActionFilter(action)}
                        >
                          {action}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                {isLoadingAdmin && adminLogs.length === 0 ? (
                  <p className="cleaning-muted">Loading system audit logs...</p>
                ) : filteredAdminLogs.length === 0 ? (
                  <div className="empty-state-box">
                    <p className="cleaning-muted">
                      {adminLogs.length === 0
                        ? 'No system audit logs found.'
                        : 'No system logs match your current filter.'}
                    </p>
                    {(adminSearch || adminActionFilter !== 'all') && (
                      <button
                        type="button"
                        className="btn btn--secondary btn--sm"
                        onClick={() => {
                          setAdminSearch('');
                          setAdminActionFilter('all');
                        }}
                      >
                        Clear filters
                      </button>
                    )}
                  </div>
                ) : (
                  <div className="audit-table-wrap">
                    <table className="audit-table">
                      <thead>
                        <tr>
                          <th>User</th>
                          <th>Action</th>
                          <th>Status</th>
                          <th>Session</th>
                          <th>Detail</th>
                          <th>Time</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredAdminLogs.map((log) => {
                          const variant = getStatusVariant(log.status);
                          return (
                            <tr key={log.id}>
                              <td>
                                <strong>{log.username || '—'}</strong>
                              </td>
                              <td>
                                <span className="audit-action-code">
                                  {log.action || '—'}
                                </span>
                              </td>
                              <td>
                                <span
                                  className={`audit-status-badge audit-status-badge--${variant}`}
                                >
                                  {log.status || 'unknown'}
                                </span>
                              </td>
                              <td>
                                <span
                                  className="audit-session-code"
                                  title={log.session_id || ''}
                                >
                                  {truncateSessionId(log.session_id)}
                                </span>
                              </td>
                              <td className="audit-detail-cell">
                                {log.detail || '—'}
                              </td>
                              <td className="audit-time-cell tabular-nums">
                                {formatTimestamp(log.created_at)}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
