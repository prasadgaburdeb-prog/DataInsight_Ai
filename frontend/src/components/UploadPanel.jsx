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
        <p className="dropzone-title">
          {isUploading ? 'Uploading and profiling dataset...' : 'Drop a CSV or XLSX file here'}
        </p>
        <p className="dropzone-subtitle">
          {isUploading
            ? 'Validating format, headers, dimensions, and column types.'
            : 'or click to browse from your computer (up to 10 MB, 500,000 rows, 100 columns)'}
        </p>
      </div>

      {displayError && (
        <div className="alert alert--error" role="alert">
          <strong>Upload failed:</strong> {displayError}
        </div>
      )}
    </section>
  );
}
