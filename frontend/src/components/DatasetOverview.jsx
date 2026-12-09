export default function DatasetOverview({
  filename,
  overview,
  onReset,
  onExportPdf,
  isExportingPdf = false,
  exportError = '',
  disabled = false,
}) {
  if (!overview) return null;

  const totalMissing = Object.values(overview.null_counts || {}).reduce(
    (acc, val) => acc + (Number(val) || 0),
    0
  );
  const numericSet = new Set(overview.numeric_columns || []);
  const actionsDisabled = disabled || isExportingPdf;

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
            {isExportingPdf ? 'Exporting...' : 'Export PDF'}
          </button>
          <button
            type="button"
            className="btn btn--secondary btn--sm"
            onClick={onReset}
            disabled={actionsDisabled}
          >
            New Dataset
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
          <span className="stat-label">Rows</span>
          <span className="stat-value">{overview.row_count.toLocaleString()}</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Columns</span>
          <span className="stat-value">{overview.column_count.toLocaleString()}</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Missing Cells</span>
          <span className="stat-value">{totalMissing.toLocaleString()}</span>
        </div>
        <div className="stat-card">
          <span className="stat-label">Duplicate Rows</span>
          <span className="stat-value">{overview.duplicate_row_count.toLocaleString()}</span>
        </div>
      </div>

      {Array.isArray(overview.warnings) && overview.warnings.length > 0 && (
        <div className="alert alert--warning" role="status">
          <strong>Data quality notes:</strong>
          <ul className="warning-list">
            {overview.warnings.map((warning, idx) => (
              <li key={idx}>{warning}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="columns-section">
        <h3>Columns ({overview.columns.length})</h3>
        <div className="columns-list">
          {overview.columns.map((col) => {
            const dtype = overview.dtypes?.[col] || 'unknown';
            const nullCount = overview.null_counts?.[col] ?? 0;
            const isNumeric = numericSet.has(col);
            return (
              <div key={col} className="column-row">
                <div className="column-main">
                  <span className="column-name">{col}</span>
                  <span className={`tag ${isNumeric ? 'tag--numeric' : 'tag--categorical'}`}>
                    {isNumeric ? 'numeric' : 'categorical'}
                  </span>
                </div>
                <div className="column-meta">
                  <span className="dtype-pill">{dtype}</span>
                  <span className="null-pill">
                    {nullCount === 0 ? '0 nulls' : `${nullCount.toLocaleString()} nulls`}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </section>
  );
}
