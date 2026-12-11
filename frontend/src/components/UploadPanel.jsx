import { useRef, useState } from 'react';

const MAX_SIZE_BYTES = 10 * 1024 * 1024;
const ALLOWED_EXTENSIONS = ['.csv', '.xlsx'];

function hasSupportedExtension(filename) {
  const lower = (filename || '').toLowerCase();
  return ALLOWED_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

export default function UploadPanel({ onUpload, isUploading, error }) {
  const fileInputRef = useRef(null);
  const [isDragging, setIsDragging] = useState(false);
  const [localError, setLocalError] = useState('');

  const handleSelectedFile = (file) => {
    if (!file || isUploading) return;
    setLocalError('');

    if (!hasSupportedExtension(file.name)) {
      setLocalError('Unsupported file format. Please choose a .csv or .xlsx file.');
      return;
    }
    if (file.size === 0) {
      setLocalError('The selected file is empty. Please choose a valid dataset.');
      return;
    }
    if (file.size > MAX_SIZE_BYTES) {
      setLocalError('File exceeds the 10 MB upload limit. Please select a smaller file.');
      return;
    }

    onUpload(file);
  };

  const handleInputChange = (event) => {
    const file = event.target.files?.[0];
    handleSelectedFile(file);
    event.target.value = '';
  };

  const handleDragOver = (event) => {
    event.preventDefault();
    if (!isUploading) setIsDragging(true);
  };

  const handleDragLeave = (event) => {
    event.preventDefault();
    setIsDragging(false);
  };

  const handleDrop = (event) => {
    event.preventDefault();
    setIsDragging(false);
    const file = event.dataTransfer.files?.[0];
    handleSelectedFile(file);
  };

  const displayError = localError || error;

  return (
    <section className="panel upload-panel" aria-label="Dataset upload">
      <div className="panel-header">
        <h2>Upload Dataset</h2>
        <span className="badge">CSV / XLSX &middot; Max 10 MB</span>
      </div>

      <div
        className={`dropzone ${isDragging ? 'dropzone--active' : ''} ${
          isUploading ? 'dropzone--disabled' : ''
        }`}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
        onClick={() => !isUploading && fileInputRef.current?.click()}
        role="button"
        tabIndex={isUploading ? -1 : 0}
        onKeyDown={(e) => {
          if (!isUploading && (e.key === 'Enter' || e.key === ' ')) {
            e.preventDefault();
            fileInputRef.current?.click();
          }
        }}
        aria-disabled={isUploading}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept=".csv,.xlsx"
          onChange={handleInputChange}
          disabled={isUploading}
          className="sr-only"
          aria-label="Choose CSV or XLSX file"
        />

        <div className="dropzone-icon" aria-hidden="true">
          {isUploading ? (
            <svg
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
              className="icon-spin"
            >
              <path d="M21 12a9 9 0 1 1-6.219-8.56" />
            </svg>
          ) : (
            <svg
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
              <polyline points="17 8 12 3 7 8" />
              <line x1="12" y1="3" x2="12" y2="15" />
            </svg>
          )}
        </div>

        <p className="dropzone-title">
          {isUploading
            ? 'Uploading and profiling dataset...'
            : isDragging
            ? 'Release to upload dataset'
            : 'Drop a CSV or XLSX file here'}
        </p>
        <p className="dropzone-subtitle">
          {isUploading
            ? 'Validating format, headers, dimensions, and column types.'
            : 'or click to browse from your device (up to 500k rows, 100 columns)'}
        </p>

        <div className="dropzone-badges" aria-hidden="true">
          <span className="format-pill">.CSV</span>
          <span className="format-pill">.XLSX</span>
          <span className="format-pill">Max 10 MB</span>
        </div>
      </div>

      {displayError && (
        <div className="alert alert--error" role="alert">
          <strong>Upload failed:</strong> {displayError}
        </div>
      )}
    </section>
  );
}
