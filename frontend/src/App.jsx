import { useRef, useState } from 'react';
import {
  ApiError,
  exportPdfReport,
  sendChatQuestion,
  uploadDataset,
} from './api/client';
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

export default function App() {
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

  const handleUpload = async (file) => {
    if (uploadInFlightRef.current) return;
    uploadInFlightRef.current = true;
    setIsUploading(true);
    setUploadError('');
    setChatError('');
    setExportError('');

    try {
      const data = await uploadDataset(file);
      setSessionId(data.session_id);
      setFilename(data.filename);
      setOverview(data.overview);
      setMessages([]);
      setActiveSidebarTab('overview');
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.message
          : 'Unexpected error while uploading the dataset.';
      setUploadError(msg);
    } finally {
      setIsUploading(false);
      uploadInFlightRef.current = false;
    }
  };

  const handleSendQuestion = async (questionText) => {
    if (!sessionId || chatInFlightRef.current) return;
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
      const data = await sendChatQuestion(sessionId, questionText);
      const assistantMsg = {
        id: `assistant-${Date.now()}`,
        role: 'assistant',
        content: data.answer,
        toolSummary: data.tool_summary || [],
        charts: data.charts || [],
      };
      setMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
        setChatError(
          'Your dataset session expired (the server may have restarted). Please click "New Dataset" and upload your file again.'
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
    if (!sessionId || exportInFlightRef.current || isSending) return;
    exportInFlightRef.current = true;
    setIsExportingPdf(true);
    setExportError('');

    try {
      const reportEntries = buildReportEntries(messages).slice(-50);
      const { blob, filename: reportFilename } = await exportPdfReport(
        sessionId,
        reportEntries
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
      if (err instanceof ApiError && err.code === 'SESSION_NOT_FOUND') {
        setExportError(
          'Your dataset session expired (the server may have restarted). Please click "New Dataset" and upload your file again.'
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
    setSessionId(null);
    setFilename('');
    setOverview(null);
    setMessages([]);
    setActiveSidebarTab('overview');
    setUploadError('');
    setChatError('');
    setExportError('');
  };

  return (
    <div className="app-shell">
      <header className="app-header">
        <div>
          <h1>DataInsight AI</h1>
          <p className="app-tagline">
            Grounded tabular data analysis powered by Gemini &amp; deterministic Pandas tools
          </p>
        </div>
      </header>

      <main className="app-main">
        <aside className="sidebar">
          {!sessionId ? (
            <UploadPanel
              onUpload={handleUpload}
              isUploading={isUploading}
              error={uploadError}
            />
          ) : (
            <div className="sidebar-stack">
              <div className="sidebar-tabs" role="tablist" aria-label="Dataset workspace tabs">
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
    </div>
  );
}
