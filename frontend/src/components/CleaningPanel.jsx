import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  applyCleaning,
  exportCleanedDataset,
  fetchDataQuality,
  previewCleaning,
  resetDatasetToOriginal,
  undoCleaning,
} from '../api/client';

const OPERATIONS = [
  { value: 'drop_duplicates', label: 'Drop duplicate rows' },
  { value: 'drop_missing_rows', label: 'Drop rows with missing values' },
  { value: 'fill_missing', label: 'Fill missing values' },
  { value: 'trim_whitespace', label: 'Trim whitespace' },
  { value: 'cap_outliers_iqr', label: 'Cap outliers (IQR)' },
];

const FILL_STRATEGIES = [
  { value: 'mean', label: 'Mean (numeric)', numericOnly: true },
  { value: 'median', label: 'Median (numeric)', numericOnly: true },
  { value: 'mode', label: 'Mode (most frequent)', numericOnly: false },
  { value: 'constant', label: 'Constant value', numericOnly: false },
];

function formatNumber(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) {
    return '—';
  }
  return Number(val).toLocaleString();
}

export default function CleaningPanel({
  sessionId,
  authToken,
  onAuthExpired,
  filename,
  overview,
  onOverviewChange,
  disabled,
}) {
  const [quality, setQuality] = useState(null);
  const [isLoadingQuality, setIsLoadingQuality] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  const [exportingFormat, setExportingFormat] = useState(null);
  const [exportError, setExportError] = useState('');
  const [error, setError] = useState('');
  const [statusMessage, setStatusMessage] = useState('');

  const [operation, setOperation] = useState('drop_duplicates');
  const [column, setColumn] = useState('');
  const [strategy, setStrategy] = useState('mode');
  const [fillValue, setFillValue] = useState('');
  const [preview, setPreview] = useState(null);

  const [openGroups, setOpenGroups] = useState({
    missing: true,
    outliers: true,
    types: true,
  });

  const actionInFlightRef = useRef(false);
  const exportInFlightRef = useRef(false);

  const toggleGroup = (key) => {
    setOpenGroups((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const allColumns = useMemo(() => overview?.columns || [], [overview]);
  const numericColumns = useMemo(() => overview?.numeric_columns || [], [overview]);
  const numericSet = useMemo(() => new Set(numericColumns), [numericColumns]);
  const textColumns = useMemo(
    () => allColumns.filter((col) => !numericSet.has(col)),
    [allColumns, numericSet]
  );

  useEffect(() => {
    if (!sessionId) return;
    let cancelled = false;

    const loadQuality = async () => {
      setIsLoadingQuality(true);
      setError('');
      try {
        const data = await fetchDataQuality(sessionId, authToken);
        if (!cancelled) {
          setQuality(data);
        }
      } catch (err) {
        if (!cancelled) {
          if (
            err instanceof ApiError &&
            (err.status === 401 || err.code === 'AUTH_REQUIRED')
          ) {
            onAuthExpired?.(err.message);
          } else if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
            setError(
              'Your dataset session expired. Please click "New Dataset" in Overview and upload your file again.'
            );
          } else {
            setError(
              err instanceof ApiError
                ? err.message
                : 'Unable to load data-quality diagnostics.'
            );
          }
        }
      } finally {
        if (!cancelled) {
          setIsLoadingQuality(false);
        }
      }
    };

    loadQuality();
    return () => {
      cancelled = true;
    };
  }, [sessionId, authToken]);

  const handleOperationChange = (nextOp) => {
    setOperation(nextOp);
    setPreview(null);
    setError('');
    setStatusMessage('');

    if (nextOp === 'fill_missing') {
      const defaultCol = allColumns[0] || '';
      setColumn(defaultCol);
      setStrategy(numericSet.has(defaultCol) ? 'median' : 'mode');
    } else if (nextOp === 'cap_outliers_iqr') {
      setColumn(numericColumns[0] || '');
    } else {
      setColumn('');
    }
    setFillValue('');
  };

  const handleColumnChange = (nextCol) => {
    setColumn(nextCol);
    setPreview(null);
    setError('');
    if (
      operation === 'fill_missing' &&
      !numericSet.has(nextCol) &&
      (strategy === 'mean' || strategy === 'median')
    ) {
      setStrategy('mode');
    }
  };

  const handleStrategyChange = (nextStrategy) => {
    setStrategy(nextStrategy);
    setPreview(null);
    setError('');
  };

  const handleFillValueChange = (nextVal) => {
    setFillValue(nextVal);
    setPreview(null);
    setError('');
  };

  const buildPayload = () => {
    const payload = {
      operation,
      column: null,
      strategy: null,
      fill_value: null,
    };

    if (operation === 'drop_missing_rows' || operation === 'trim_whitespace') {
      payload.column = column || null;
    } else if (operation === 'fill_missing') {
      payload.column = column || null;
      payload.strategy = strategy;
      if (strategy === 'constant') {
        payload.fill_value = fillValue;
      }
    } else if (operation === 'cap_outliers_iqr') {
      payload.column = column || null;
    }

    return payload;
  };

  const isFormValid = () => {
    if (!sessionId) return false;
    if (operation === 'fill_missing') {
      if (!column) return false;
      if (strategy === 'constant' && fillValue === '') return false;
    }
    if (operation === 'cap_outliers_iqr' && !column) {
      return false;
    }
    return true;
  };

  const handleError = (err, fallbackMessage) => {
    if (
      err instanceof ApiError &&
      (err.status === 401 || err.code === 'AUTH_REQUIRED')
    ) {
      onAuthExpired?.(err.message);
    } else if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
      setError(
        'Your dataset session expired. Please click "New Dataset" in Overview and upload your file again.'
      );
    } else {
      setError(err instanceof ApiError ? err.message : fallbackMessage);
    }
  };

  const handlePreview = async (event) => {
    event.preventDefault();
    if (!isFormValid() || actionInFlightRef.current || disabled) return;

    actionInFlightRef.current = true;
    setIsBusy(true);
    setError('');
    setStatusMessage('');

    try {
      const result = await previewCleaning(sessionId, buildPayload(), authToken);
      setPreview(result);
    } catch (err) {
      setPreview(null);
      handleError(err, 'Unable to preview the cleaning operation.');
    } finally {
      setIsBusy(false);
      actionInFlightRef.current = false;
    }
  };

  const handleApply = async () => {
    if (!preview || actionInFlightRef.current || disabled) return;

    actionInFlightRef.current = true;
    setIsBusy(true);
    setError('');
    setStatusMessage('');

    try {
      const result = await applyCleaning(sessionId, buildPayload(), authToken);
      setQuality(result.quality);
      if (result.overview && onOverviewChange) {
        onOverviewChange(result.overview);
      }
      setPreview(null);
      setStatusMessage(result.message || 'Cleaning transformation applied.');
    } catch (err) {
      handleError(err, 'Unable to apply the cleaning operation.');
    } finally {
      setIsBusy(false);
      actionInFlightRef.current = false;
    }
  };

  const handleUndo = async () => {
    if (!quality?.can_undo || actionInFlightRef.current || disabled) return;

    actionInFlightRef.current = true;
    setIsBusy(true);
    setError('');
    setStatusMessage('');

    try {
      const result = await undoCleaning(sessionId, authToken);
      setQuality(result.quality);
      if (result.overview && onOverviewChange) {
        onOverviewChange(result.overview);
      }
      setPreview(null);
      setStatusMessage(result.message || 'Reverted the last cleaning step.');
    } catch (err) {
      handleError(err, 'Unable to undo the last cleaning step.');
    } finally {
      setIsBusy(false);
      actionInFlightRef.current = false;
    }
  };

  const handleResetToOriginal = async () => {
    if (!quality?.is_modified || actionInFlightRef.current || disabled) return;

    actionInFlightRef.current = true;
    setIsBusy(true);
    setError('');
    setStatusMessage('');

    try {
      const result = await resetDatasetToOriginal(sessionId, authToken);
      setQuality(result.quality);
      if (result.overview && onOverviewChange) {
        onOverviewChange(result.overview);
      }
      setPreview(null);
      setStatusMessage(result.message || 'Dataset restored to original version.');
    } catch (err) {
      handleError(err, 'Unable to reset dataset to original.');
    } finally {
      setIsBusy(false);
      actionInFlightRef.current = false;
    }
  };

  const handleExportDataset = async (format) => {
    if (
      !sessionId ||
      exportInFlightRef.current ||
      disabled ||
      isBusy ||
      isLoadingQuality
    ) {
      return;
    }

    exportInFlightRef.current = true;
    setExportingFormat(format);
    setExportError('');

    try {
      const { blob, filename: downloadName } = await exportCleanedDataset(
        sessionId,
        format,
        authToken
      );
      const objectUrl = URL.createObjectURL(blob);
      try {
        const link = document.createElement('a');
        link.href = objectUrl;
        link.download = downloadName || `dataset.${format}`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
      } finally {
        URL.revokeObjectURL(objectUrl);
      }
    } catch (err) {
      if (
        err instanceof ApiError &&
        (err.status === 401 || err.code === 'AUTH_REQUIRED')
      ) {
        onAuthExpired?.(err.message);
      } else if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
        setExportError(
          'Your dataset session expired. Please click "New Dataset" in Overview and upload your file again.'
        );
      } else {
        setExportError(
          err instanceof ApiError
            ? err.message
            : `Unable to export dataset as ${format.toUpperCase()}.`
        );
      }
    } finally {
      setExportingFormat(null);
      exportInFlightRef.current = false;
    }
  };

  const controlsDisabled = Boolean(disabled || isBusy || isLoadingQuality);
  const versionLabel = quality?.is_modified
    ? `v${quality.version_number}`
    : 'Original';

  const duplicateCount = quality?.duplicate_row_count ?? 0;
  const missingValues = quality?.missing_values || [];
  const outliers = quality?.outliers || [];
  const inconsistentTypes = quality?.inconsistent_types || [];
  const appliedSteps = quality?.applied_steps || [];

  const availableStrategies = FILL_STRATEGIES.filter(
    (item) => !item.numericOnly || numericSet.has(column)
  );

  return (
    <section className="panel cleaning-panel" aria-label="Data cleaning">
      <div className="panel-header">
        <div className="overview-title-group">
          <h2>Data Cleaning</h2>
          {filename && (
            <p className="filename-label" title={filename}>
              {filename}
            </p>
          )}
        </div>
        <span
          className={`badge ${
            quality?.is_modified ? 'badge--modified' : 'badge--original'
          }`}
          aria-label={`Dataset version ${versionLabel}`}
        >
          {versionLabel}
        </span>
      </div>

      {isLoadingQuality && !quality ? (
        <p className="cleaning-muted">Analyzing dataset quality...</p>
      ) : (
        <>
          <div className="cleaning-section">
            <h3>Detected Issues</h3>
            <div className="quality-grid">
              <div
                className={`quality-card ${
                  duplicateCount > 0 ? 'quality-card--warn' : 'quality-card--ok'
                }`}
              >
                <span className="stat-label">Duplicate Rows</span>
                <span className="quality-value tabular-nums">
                  {formatNumber(duplicateCount)}
                </span>
              </div>
              <div
                className={`quality-card ${
                  missingValues.length > 0
                    ? 'quality-card--warn'
                    : 'quality-card--ok'
                }`}
              >
                <span className="stat-label">Cols w/ Nulls</span>
                <span className="quality-value tabular-nums">
                  {missingValues.length}
                </span>
              </div>
              <div
                className={`quality-card ${
                  outliers.length > 0 ? 'quality-card--warn' : 'quality-card--ok'
                }`}
              >
                <span className="stat-label">Outlier Cols</span>
                <span className="quality-value tabular-nums">
                  {outliers.length}
                </span>
              </div>
              <div
                className={`quality-card ${
                  inconsistentTypes.length > 0
                    ? 'quality-card--warn'
                    : 'quality-card--ok'
                }`}
              >
                <span className="stat-label">Type Issues</span>
                <span className="quality-value tabular-nums">
                  {inconsistentTypes.length}
                </span>
              </div>
            </div>

            {missingValues.length > 0 && (
              <div className="quality-group">
                <button
                  type="button"
                  className="quality-group-toggle"
                  onClick={() => toggleGroup('missing')}
                  aria-expanded={openGroups.missing}
                >
                  <span className="quality-group-title">
                    Missing Values
                    <span className="count-pill count-pill--warning">
                      {missingValues.length}
                    </span>
                  </span>
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={`chevron-icon ${
                      openGroups.missing ? 'chevron-icon--open' : ''
                    }`}
                    aria-hidden="true"
                  >
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                </button>
                {openGroups.missing && (
                  <ul className="quality-list">
                    {missingValues.map((item) => (
                      <li key={item.column}>
                        <strong>{item.column}</strong>:{' '}
                        <span className="tabular-nums">
                          {formatNumber(item.null_count)} ({item.null_percentage}%)
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {outliers.length > 0 && (
              <div className="quality-group">
                <button
                  type="button"
                  className="quality-group-toggle"
                  onClick={() => toggleGroup('outliers')}
                  aria-expanded={openGroups.outliers}
                >
                  <span className="quality-group-title">
                    Numeric Outliers (IQR)
                    <span className="count-pill count-pill--warning">
                      {outliers.length}
                    </span>
                  </span>
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={`chevron-icon ${
                      openGroups.outliers ? 'chevron-icon--open' : ''
                    }`}
                    aria-hidden="true"
                  >
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                </button>
                {openGroups.outliers && (
                  <ul className="quality-list">
                    {outliers.map((item) => (
                      <li key={item.column}>
                        <strong>{item.column}</strong>:{' '}
                        <span className="tabular-nums">
                          {formatNumber(item.outlier_count)} outside [
                          {item.lower_bound}, {item.upper_bound}]
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {inconsistentTypes.length > 0 && (
              <div className="quality-group">
                <button
                  type="button"
                  className="quality-group-toggle"
                  onClick={() => toggleGroup('types')}
                  aria-expanded={openGroups.types}
                >
                  <span className="quality-group-title">
                    Inconsistent Types
                    <span className="count-pill count-pill--warning">
                      {inconsistentTypes.length}
                    </span>
                  </span>
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    className={`chevron-icon ${
                      openGroups.types ? 'chevron-icon--open' : ''
                    }`}
                    aria-hidden="true"
                  >
                    <polyline points="6 9 12 15 18 9" />
                  </svg>
                </button>
                {openGroups.types && (
                  <ul className="quality-list">
                    {inconsistentTypes.map((item) => (
                      <li key={item.column}>
                        <strong>{item.column}</strong>: {item.details}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {missingValues.length === 0 &&
              outliers.length === 0 &&
              inconsistentTypes.length === 0 &&
              duplicateCount === 0 && (
                <div className="quality-clean-banner">
                  <svg
                    width="15"
                    height="15"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2.2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14" />
                    <polyline points="22 4 12 14.01 9 11.01" />
                  </svg>
                  <span>No data-quality issues detected.</span>
                </div>
              )}
          </div>

          <form className="cleaning-form" onSubmit={handlePreview}>
            <h3>Transform Dataset</h3>

            <label className="form-field">
              <span className="form-label">Operation</span>
              <select
                className="form-control"
                value={operation}
                onChange={(e) => handleOperationChange(e.target.value)}
                disabled={controlsDisabled}
              >
                {OPERATIONS.map((op) => (
                  <option key={op.value} value={op.value}>
                    {op.label}
                  </option>
                ))}
              </select>
            </label>

            {operation === 'drop_missing_rows' && (
              <label className="form-field">
                <span className="form-label">Column (optional)</span>
                <select
                  className="form-control"
                  value={column}
                  onChange={(e) => handleColumnChange(e.target.value)}
                  disabled={controlsDisabled}
                >
                  <option value="">All columns</option>
                  {allColumns.map((col) => (
                    <option key={col} value={col}>
                      {col}
                    </option>
                  ))}
                </select>
              </label>
            )}

            {operation === 'trim_whitespace' && (
              <label className="form-field">
                <span className="form-label">Column (optional)</span>
                <select
                  className="form-control"
                  value={column}
                  onChange={(e) => handleColumnChange(e.target.value)}
                  disabled={controlsDisabled}
                >
                  <option value="">All text columns</option>
                  {(textColumns.length > 0 ? textColumns : allColumns).map((col) => (
                    <option key={col} value={col}>
                      {col}
                    </option>
                  ))}
                </select>
              </label>
            )}

            {operation === 'fill_missing' && (
              <>
                <label className="form-field">
                  <span className="form-label">Target column</span>
                  <select
                    className="form-control"
                    value={column}
                    onChange={(e) => handleColumnChange(e.target.value)}
                    disabled={controlsDisabled}
                  >
                    {allColumns.map((col) => (
                      <option key={col} value={col}>
                        {col}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="form-field">
                  <span className="form-label">Fill strategy</span>
                  <select
                    className="form-control"
                    value={strategy}
                    onChange={(e) => handleStrategyChange(e.target.value)}
                    disabled={controlsDisabled}
                  >
                    {availableStrategies.map((item) => (
                      <option key={item.value} value={item.value}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>

                {strategy === 'constant' && (
                  <label className="form-field">
                    <span className="form-label">Constant value</span>
                    <input
                      type="text"
                      className="form-control"
                      value={fillValue}
                      onChange={(e) => handleFillValueChange(e.target.value)}
                      placeholder="Enter replacement value"
                      disabled={controlsDisabled}
                    />
                  </label>
                )}
              </>
            )}

            {operation === 'cap_outliers_iqr' && (
              <label className="form-field">
                <span className="form-label">Numeric column</span>
                {numericColumns.length === 0 ? (
                  <p className="cleaning-muted">No numeric columns available.</p>
                ) : (
                  <select
                    className="form-control"
                    value={column}
                    onChange={(e) => handleColumnChange(e.target.value)}
                    disabled={controlsDisabled}
                  >
                    {numericColumns.map((col) => (
                      <option key={col} value={col}>
                        {col}
                      </option>
                    ))}
                  </select>
                )}
              </label>
            )}

            <div className="cleaning-actions">
              <button
                type="submit"
                className="btn btn--secondary"
                disabled={controlsDisabled || !isFormValid()}
              >
                {isBusy && !preview ? 'Previewing...' : 'Preview'}
              </button>
              <button
                type="button"
                className="btn btn--primary"
                onClick={handleApply}
                disabled={controlsDisabled || !preview}
              >
                Apply Change
              </button>
            </div>
          </form>

          {preview && (
            <div className="preview-card" role="region" aria-label="Cleaning preview">
              <div className="preview-card-header">
                <p className="preview-title">Preview (not yet applied)</p>
                <div className="preview-diff-badges">
                  <span className="diff-badge tabular-nums">
                    {formatNumber(preview.rows_affected)} rows
                  </span>
                  <span className="diff-badge tabular-nums">
                    {formatNumber(preview.cells_affected)} cells
                  </span>
                </div>
              </div>
              <p className="preview-desc">{preview.description}</p>
              <dl className="preview-metrics tabular-nums">
                <div>
                  <dt>Rows</dt>
                  <dd>
                    {formatNumber(preview.before_row_count)} →{' '}
                    <strong>{formatNumber(preview.after_row_count)}</strong>
                  </dd>
                </div>
                <div>
                  <dt>Missing Cells</dt>
                  <dd>
                    {formatNumber(preview.before_null_total)} →{' '}
                    <strong>{formatNumber(preview.after_null_total)}</strong>
                  </dd>
                </div>
                <div>
                  <dt>Duplicate Rows</dt>
                  <dd>
                    {formatNumber(preview.before_duplicate_rows)} →{' '}
                    <strong>{formatNumber(preview.after_duplicate_rows)}</strong>
                  </dd>
                </div>
              </dl>

              {Array.isArray(preview.warnings) && preview.warnings.length > 0 && (
                <ul className="warning-list preview-warnings">
                  {preview.warnings.map((warn, idx) => (
                    <li key={idx}>{warn}</li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {error && (
            <div className="alert alert--error" role="alert">
              {error}
            </div>
          )}

          {statusMessage && (
            <div className="alert alert--success" role="status">
              {statusMessage}
            </div>
          )}

          <div className="version-controls">
            <button
              type="button"
              className="btn btn--secondary btn--undo"
              onClick={handleUndo}
              disabled={controlsDisabled || !quality?.can_undo}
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
                <polyline points="9 14 4 9 9 4" />
                <path d="M20 20v-7a4 4 0 0 0-4-4H4" />
              </svg>
              <span>Undo Last</span>
            </button>
            <button
              type="button"
              className="btn btn--secondary btn--reset"
              onClick={handleResetToOriginal}
              disabled={controlsDisabled || !quality?.is_modified}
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
                <path d="M3 12a9 9 0 1 0 3-6.7L3 8" />
                <polyline points="3 3 3 8 8 8" />
              </svg>
              <span>Reset to Original</span>
            </button>
          </div>

          <div className="cleaning-export-bar" role="region" aria-label="Export active dataset">
            <div className="cleaning-export-header">
              <h3>Export Active Dataset</h3>
              <span className="cleaning-export-hint">
                Downloads the current {versionLabel} version
              </span>
            </div>
            <div className="cleaning-export-actions">
              <button
                type="button"
                className="btn btn--secondary btn--download"
                onClick={() => handleExportDataset('csv')}
                disabled={controlsDisabled || Boolean(exportingFormat)}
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
                <span>
                  {exportingFormat === 'csv' ? 'Downloading CSV...' : 'Download CSV'}
                </span>
              </button>
              <button
                type="button"
                className="btn btn--secondary btn--download"
                onClick={() => handleExportDataset('xlsx')}
                disabled={controlsDisabled || Boolean(exportingFormat)}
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
                <span>
                  {exportingFormat === 'xlsx' ? 'Downloading XLSX...' : 'Download XLSX'}
                </span>
              </button>
            </div>
            {exportError && (
              <div className="alert alert--error" role="alert">
                {exportError}
              </div>
            )}
          </div>

          {appliedSteps.length > 0 && (
            <div className="cleaning-section applied-steps-section">
              <h3>Applied Steps ({appliedSteps.length})</h3>
              <ol className="applied-steps-timeline">
                {appliedSteps.map((step, idx) => (
                  <li key={`${idx}-${step}`} className="timeline-step">
                    <span className="timeline-index tabular-nums">{idx + 1}</span>
                    <span className="timeline-text">{step}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </>
      )}
    </section>
  );
}
