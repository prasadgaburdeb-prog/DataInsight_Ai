import { useMemo, useState } from 'react';

export default function DatasetOverview({
  filename,
  overview,
  onReset,
  onExportPdf,
  isExportingPdf = false,
  exportError = '',
  disabled = false,
}) {
  const [searchQuery, setSearchQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState('all');
  const [warningsExpanded, setWarningsExpanded] = useState(() => {
    const count = Array.isArray(overview?.warnings) ? overview.warnings.length : 0;
    return count <= 2;
  });

  const columns = overview?.columns || [];
  const numericSet = useMemo(
    () => new Set(overview?.numeric_columns || []),
    [overview?.numeric_columns]
  );

  const filteredColumns = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return columns.filter((col) => {
      const isNumeric = numericSet.has(col);
      if (typeFilter === 'numeric' && !isNumeric) return false;
      if (typeFilter === 'categorical' && isNumeric) return false;
      if (query) {
        const dtype = String(overview?.dtypes?.[col] || '').toLowerCase();
        return (
          col.toLowerCase().includes(query) || dtype.includes(query)
        );
      }
      return true;
    });
  }, [columns, numericSet, overview?.dtypes, searchQuery, typeFilter]);

  if (!overview) return null;

  const totalMissing = Object.values(overview.null_counts || {}).reduce(
    (acc, val) => acc + (Number(val) || 0),
    0
  );
  const numericCount = columns.filter((col) => numericSet.has(col)).length;
  const categoricalCount = columns.length - numericCount;
  const warnings = Array.isArray(overview.warnings) ? overview.warnings : [];
  const actionsDisabled = disabled || isExportingPdf;
  const hasActiveFilter = Boolean(searchQuery.trim()) || typeFilter !== 'all';

  return (
    <section className="panel overview-panel" aria-label="Dataset overview">
      <div className="panel-header overview-header">
        <div className="overview-title-group">
          <h2>Dataset Overview</h2>
          <p className="filename-label" title={filename}>
            {filename}
          </p>
        </div>
        <div className="overview-actions">
          <button
            type="button"
            className="btn btn--primary btn--sm"
            onClick={onExportPdf}
            disabled={actionsDisabled}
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
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="7 10 12 15 17 10" />
              <line x1="12" y1="15" x2="12" y2="3" />
            </svg>
            <span>{isExportingPdf ? 'Exporting...' : 'Export PDF'}</span>
          </button>
          <button
            type="button"
            className="btn btn--secondary btn--sm"
            onClick={onReset}
            disabled={actionsDisabled}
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
              <path d="M12 5v14" />
              <path d="M5 12h14" />
            </svg>
            <span>New Dataset</span>
          </button>
        </div>
      </div>

      {exportError && (
        <div className="alert alert--error overview-alert" role="alert">
          {exportError}
        </div>
      )}

      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Rows</span>
            <span className="stat-icon stat-icon--primary" aria-hidden="true">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <line x1="3" y1="6" x2="21" y2="6" />
                <line x1="3" y1="12" x2="21" y2="12" />
                <line x1="3" y1="18" x2="21" y2="18" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">
            {overview.row_count.toLocaleString()}
          </span>
        </div>

        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Columns</span>
            <span className="stat-icon stat-icon--primary" aria-hidden="true">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="3" y="3" width="18" height="18" rx="2" />
                <line x1="9" y1="3" x2="9" y2="21" />
                <line x1="15" y1="3" x2="15" y2="21" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">
            {overview.column_count.toLocaleString()}
          </span>
        </div>

        <div className={`stat-card ${totalMissing > 0 ? 'stat-card--warning' : ''}`}>
          <div className="stat-card-top">
            <span className="stat-label">Missing Cells</span>
            <span
              className={`stat-icon ${
                totalMissing > 0 ? 'stat-icon--warning' : 'stat-icon--success'
              }`}
              aria-hidden="true"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <circle cx="12" cy="12" r="10" />
                <line x1="12" y1="8" x2="12" y2="12" />
                <line x1="12" y1="16" x2="12.01" y2="16" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">
            {totalMissing.toLocaleString()}
          </span>
        </div>

        <div
          className={`stat-card ${
            overview.duplicate_row_count > 0 ? 'stat-card--warning' : ''
          }`}
        >
          <div className="stat-card-top">
            <span className="stat-label">Duplicate Rows</span>
            <span
              className={`stat-icon ${
                overview.duplicate_row_count > 0
                  ? 'stat-icon--warning'
                  : 'stat-icon--success'
              }`}
              aria-hidden="true"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <rect x="9" y="9" width="13" height="13" rx="2" />
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">
            {overview.duplicate_row_count.toLocaleString()}
          </span>
        </div>
      </div>

      {warnings.length > 0 && (
        <div className="alert alert--warning collapsible-alert" role="status">
          <button
            type="button"
            className="collapsible-trigger"
            onClick={() => setWarningsExpanded((prev) => !prev)}
            aria-expanded={warningsExpanded}
          >
            <span className="collapsible-title">
              <strong>Data quality notes</strong>
              <span className="count-pill count-pill--warning">
                {warnings.length}
              </span>
            </span>
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className={`chevron-icon ${warningsExpanded ? 'chevron-icon--open' : ''}`}
              aria-hidden="true"
            >
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </button>
          {warningsExpanded && (
            <ul className="warning-list">
              {warnings.map((warning, idx) => (
                <li key={idx}>{warning}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      <div className="columns-section">
        <div className="columns-header-row">
          <h3>Columns ({columns.length})</h3>
          {hasActiveFilter && (
            <span className="columns-count-label tabular-nums">
              Showing {filteredColumns.length} of {columns.length}
            </span>
          )}
        </div>

        <div className="columns-controls">
          <div className="search-input-wrap">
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
              type="search"
              className="form-control search-control"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter columns by name or dtype..."
              aria-label="Filter columns"
            />
            {searchQuery && (
              <button
                type="button"
                className="search-clear-btn"
                onClick={() => setSearchQuery('')}
                aria-label="Clear column search"
              >
                ×
              </button>
            )}
          </div>

          <div
            className="filter-pills"
            role="group"
            aria-label="Filter columns by type"
          >
            <button
              type="button"
              className={`filter-pill ${
                typeFilter === 'all' ? 'filter-pill--active' : ''
              }`}
              onClick={() => setTypeFilter('all')}
              aria-pressed={typeFilter === 'all'}
            >
              All ({columns.length})
            </button>
            <button
              type="button"
              className={`filter-pill ${
                typeFilter === 'numeric' ? 'filter-pill--active' : ''
              }`}
              onClick={() => setTypeFilter('numeric')}
              aria-pressed={typeFilter === 'numeric'}
            >
              Numeric ({numericCount})
            </button>
            <button
              type="button"
              className={`filter-pill ${
                typeFilter === 'categorical' ? 'filter-pill--active' : ''
              }`}
              onClick={() => setTypeFilter('categorical')}
              aria-pressed={typeFilter === 'categorical'}
            >
              Categorical ({categoricalCount})
            </button>
          </div>
        </div>

        <div className="columns-list">
          {filteredColumns.length === 0 ? (
            <div className="empty-filter-state">
              <p className="cleaning-muted">No columns match your filter.</p>
              <button
                type="button"
                className="btn btn--secondary btn--sm"
                onClick={() => {
                  setSearchQuery('');
                  setTypeFilter('all');
                }}
              >
                Clear filters
              </button>
            </div>
          ) : (
            filteredColumns.map((col) => {
              const dtype = overview.dtypes?.[col] || 'unknown';
              const nullCount = overview.null_counts?.[col] ?? 0;
              const isNumeric = numericSet.has(col);
              return (
                <div key={col} className="column-row">
                  <div className="column-main">
                    <span className="column-name">{col}</span>
                    <span
                      className={`tag ${
                        isNumeric ? 'tag--numeric' : 'tag--categorical'
                      }`}
                    >
                      {isNumeric ? 'numeric' : 'categorical'}
                    </span>
                  </div>
                  <div className="column-meta">
                    <span className="dtype-pill">{dtype}</span>
                    <span
                      className={`null-pill tabular-nums ${
                        nullCount > 0 ? 'null-pill--warn' : ''
                      }`}
                    >
                      {nullCount === 0
                        ? '0 nulls'
                        : `${nullCount.toLocaleString()} nulls`}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </section>
  );
}
