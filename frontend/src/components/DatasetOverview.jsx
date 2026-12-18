import { useMemo, useState } from 'react';

function formatBytes(bytes) {
  const num = Number(bytes) || 0;
  if (num <= 0) return '—';
  if (num < 1024) return `${num} B`;
  if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
  return `${(num / (1024 * 1024)).toFixed(2)} MB`;
}

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  const num = Number(val);
  if (Number.isInteger(num)) return num.toLocaleString();
  return num.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function getFileFormatLabel(filename) {
  const lower = (filename || '').toLowerCase();
  if (lower.endsWith('.xlsx')) return 'Excel Workbook (.xlsx)';
  if (lower.endsWith('.csv')) return 'CSV Table (.csv)';
  return 'Tabular Dataset';
}

export default function DatasetOverview({
  filename,
  overview,
  onReset,
  onExportPdf,
  onOpenChat,
  isExportingPdf = false,
  exportError = '',
  disabled = false,
}) {
  const [searchQuery, setSearchQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState('all');
  const [previewExpanded, setPreviewExpanded] = useState(true);
  const [warningsExpanded, setWarningsExpanded] = useState(() => {
    const count = Array.isArray(overview?.warnings) ? overview.warnings.length : 0;
    return count <= 2;
  });

  const columns = overview?.columns || [];
  const numericSet = useMemo(
    () => new Set(overview?.numeric_columns || []),
    [overview?.numeric_columns]
  );

  const detailsByName = useMemo(() => {
    const map = new Map();
    const list = Array.isArray(overview?.column_details) ? overview.column_details : [];
    for (const item of list) {
      if (item?.name) map.set(item.name, item);
    }
    return map;
  }, [overview?.column_details]);

  const filteredColumns = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    return columns.filter((col) => {
      const isNumeric = numericSet.has(col);
      if (typeFilter === 'numeric' && !isNumeric) return false;
      if (typeFilter === 'categorical' && isNumeric) return false;
      if (query) {
        const dtype = String(overview?.dtypes?.[col] || '').toLowerCase();
        return col.toLowerCase().includes(query) || dtype.includes(query);
      }
      return true;
    });
  }, [columns, numericSet, overview?.dtypes, searchQuery, typeFilter]);

  if (!overview) return null;

  const totalMissing = Object.values(overview.null_counts || {}).reduce(
    (acc, val) => acc + (Number(val) || 0),
    0
  );
  const totalCells = (overview.row_count || 0) * (overview.column_count || 0);
  const completenessPct =
    overview.completeness_pct !== undefined
      ? overview.completeness_pct
      : totalCells > 0
      ? Number((((totalCells - totalMissing) / totalCells) * 100).toFixed(1))
      : 100;
  const duplicatePct =
    overview.row_count > 0
      ? Number(((overview.duplicate_row_count / overview.row_count) * 100).toFixed(1))
      : 0;
  const numericCount = columns.filter((col) => numericSet.has(col)).length;
  const categoricalCount = columns.length - numericCount;
  const warnings = Array.isArray(overview.warnings) ? overview.warnings : [];
  const sampleRows = Array.isArray(overview.sample_rows) ? overview.sample_rows : [];
  const actionsDisabled = disabled || isExportingPdf;
  const hasActiveFilter = Boolean(searchQuery.trim()) || typeFilter !== 'all';

  return (
    <section className="panel overview-panel" aria-label="Dataset overview">
      <div className="panel-header overview-header">
        <div className="overview-title-group">
          <div className="overview-title-row">
            <h2>{filename}</h2>
            <span className="badge badge--neutral">{getFileFormatLabel(filename)}</span>
          </div>
          <p className="overview-subtitle">
            {numericCount} numeric &middot; {categoricalCount} categorical &middot;{' '}
            {completenessPct}% populated across {totalCells.toLocaleString()} total cells
          </p>
        </div>
        <div className="overview-actions">
          {onOpenChat && (
            <button
              type="button"
              className="btn btn--primary btn--sm btn--chat"
              onClick={onOpenChat}
              disabled={disabled}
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
                <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
              </svg>
              <span>Ask AI</span>
            </button>
          )}
          <button
            type="button"
            className="btn btn--secondary btn--sm btn--download"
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
            className="btn btn--secondary btn--sm btn--plus"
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

      {/* 6-Card Descriptive KPI Grid */}
      <div className="stats-grid stats-grid--rich">
        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Rows</span>
            <span className="stat-icon stat-icon--neutral" aria-hidden="true">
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
          <span className="stat-meta">Total records</span>
        </div>

        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Columns</span>
            <span className="stat-icon stat-icon--neutral" aria-hidden="true">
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
          <span className="stat-meta">
            {numericCount} num &middot; {categoricalCount} cat
          </span>
        </div>

        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Completeness</span>
            <span className="stat-icon stat-icon--success" aria-hidden="true">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">{completenessPct}%</span>
          <span className="stat-meta">Non-null cells</span>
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
          <span className="stat-meta">
            {totalCells > 0 ? `${((totalMissing / totalCells) * 100).toFixed(1)}% of cells` : '0%'}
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
          <span className="stat-meta">{duplicatePct}% of rows</span>
        </div>

        <div className="stat-card">
          <div className="stat-card-top">
            <span className="stat-label">Memory Size</span>
            <span className="stat-icon stat-icon--neutral" aria-hidden="true">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <ellipse cx="12" cy="5" rx="9" ry="3" />
                <path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3" />
                <path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5" />
              </svg>
            </span>
          </div>
          <span className="stat-value tabular-nums">
            {formatBytes(overview.memory_usage_bytes)}
          </span>
          <span className="stat-meta">In-memory footprint</span>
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

      {/* Sample Data Preview Table */}
      {sampleRows.length > 0 && (
        <div className="preview-table-section">
          <div className="section-toggle-header">
            <div>
              <h3>Data Preview</h3>
              <p className="section-caption">
                Showing first {sampleRows.length} of {overview.row_count.toLocaleString()} rows
              </p>
            </div>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => setPreviewExpanded((prev) => !prev)}
              aria-expanded={previewExpanded}
            >
              <span>{previewExpanded ? 'Hide Preview' : 'Show Preview'}</span>
              <svg
                width="14"
                height="14"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.2"
                strokeLinecap="round"
                strokeLinejoin="round"
                className={`chevron-icon ${previewExpanded ? 'chevron-icon--open' : ''}`}
                aria-hidden="true"
              >
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </button>
          </div>

          {previewExpanded && (
            <div className="data-table-wrap">
              <table className="data-preview-table">
                <thead>
                  <tr>
                    <th className="row-index-col">#</th>
                    {columns.map((col) => (
                      <th key={col} title={col}>
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {sampleRows.map((row, rowIdx) => (
                    <tr key={rowIdx}>
                      <td className="row-index-col tabular-nums">{rowIdx + 1}</td>
                      {columns.map((col) => {
                        const val = row?.[col];
                        const isNull = val === null || val === undefined || val === '';
                        return (
                          <td
                            key={col}
                            className={isNull ? 'cell-null' : ''}
                            title={isNull ? 'null' : String(val)}
                          >
                            {isNull ? 'null' : String(val)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Detailed Column Explorer */}
      <div className="columns-section">
        <div className="columns-header-row">
          <div>
            <h3>Column Details ({columns.length})</h3>
            <p className="section-caption">
              Inferred types, completeness, distinct counts, and value summaries
            </p>
          </div>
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

        {filteredColumns.length === 0 ? (
          <div className="empty-filter-state">
            <p>No columns match your filter.</p>
            <button
              type="button"
              className="btn btn--secondary btn--sm"
              onClick={() => {
                setSearchQuery('');
                setTypeFilter('all');
              }}
            >
              Reset filter
            </button>
          </div>
        ) : (
          <div className="columns-grid">
            {filteredColumns.map((col) => {
              const dtype = overview.dtypes?.[col] || 'unknown';
              const nullCount = overview.null_counts?.[col] ?? 0;
              const isNumeric = numericSet.has(col);
              const detail = detailsByName.get(col);
              const nullPct =
                detail?.null_pct ??
                (overview.row_count > 0
                  ? Number(((nullCount / overview.row_count) * 100).toFixed(1))
                  : 0);
              const fillPct = Math.max(0, Math.min(100, Number((100 - nullPct).toFixed(1))));

              return (
                <div key={col} className="column-card">
                  <div className="column-main">
                    <span className="column-name" title={col}>
                      {col}
                    </span>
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
                    {detail?.unique_count !== undefined && (
                      <span className="meta-chip tabular-nums">
                        {detail.unique_count.toLocaleString()} unique
                      </span>
                    )}
                    <span
                      className={`null-pill tabular-nums ${
                        nullCount > 0 ? 'null-pill--warn' : ''
                      }`}
                    >
                      {nullCount === 0
                        ? '0 nulls'
                        : `${nullCount.toLocaleString()} nulls (${nullPct}%)`}
                    </span>
                  </div>

                  <div
                    className="completeness-bar"
                    title={`${fillPct}% populated`}
                    aria-label={`${fillPct}% populated`}
                  >
                    <div
                      className={`completeness-fill ${
                        nullCount > 0 ? 'completeness-fill--warn' : ''
                      }`}
                      style={{ width: `${fillPct}%` }}
                    />
                  </div>

                  {detail && isNumeric && detail.min !== null && (
                    <div className="column-stats-row tabular-nums">
                      <span>
                        <strong>Min</strong> {formatNumber(detail.min)}
                      </span>
                      <span>
                        <strong>Mean</strong> {formatNumber(detail.mean)}
                      </span>
                      <span>
                        <strong>Median</strong> {formatNumber(detail.median)}
                      </span>
                      <span>
                        <strong>Max</strong> {formatNumber(detail.max)}
                      </span>
                    </div>
                  )}

                  {detail && !isNumeric && detail.top_value !== null && (
                    <div className="column-samples">
                      <span className="column-top-val">
                        <strong>Top:</strong> {String(detail.top_value)}{' '}
                        <span className="tabular-nums">
                          ({Number(detail.top_count || 0).toLocaleString()})
                        </span>
                      </span>
                      {Array.isArray(detail.sample_values) &&
                        detail.sample_values.length > 1 && (
                          <div className="sample-tags">
                            {detail.sample_values.map((sv, i) => (
                              <span key={i} className="sample-tag">
                                {String(sv)}
                              </span>
                            ))}
                          </div>
                        )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
