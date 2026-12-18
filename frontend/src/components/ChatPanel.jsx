import { useEffect, useRef, useState } from 'react';
import PlotlyChart from './PlotlyChart';

const MAX_QUESTION_LENGTH = 2000;

export default function ChatPanel({
  sessionId,
  overview,
  messages,
  isSending,
  error,
  onSendQuestion,
  onPause,
  onClose,
}) {
  const [question, setQuestion] = useState('');
  const [localError, setLocalError] = useState('');
  const [copiedId, setCopiedId] = useState(null);
  const messagesEndRef = useRef(null);
  const inputRef = useRef(null);
  const copyTimerRef = useRef(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isSending]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) {
        clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const isDisabled = !sessionId || isSending;

  const handleCopyAnswer = async (msgId, text) => {
    if (!text) return;
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        setCopiedId(msgId);
        if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
        copyTimerRef.current = setTimeout(() => {
          setCopiedId((current) => (current === msgId ? null : current));
        }, 1800);
      }
    } catch {
      // Clipboard API unavailable or permission denied
    }
  };

  const handleSelectPrompt = (promptText) => {
    setQuestion(promptText);
    if (localError) setLocalError('');
    inputRef.current?.focus();
  };

  const handleSubmit = (event) => {
    event.preventDefault();
    if (isDisabled) return;

    const trimmed = question.trim();
    if (!trimmed) {
      setLocalError('Please enter a question about your dataset.');
      return;
    }
    if (trimmed.length > MAX_QUESTION_LENGTH) {
      setLocalError(`Question must be ${MAX_QUESTION_LENGTH} characters or fewer.`);
      return;
    }

    setLocalError('');
    setQuestion('');
    onSendQuestion(trimmed);
  };

  const samplePrompts = overview
    ? [
        'How many rows, columns, and duplicate rows are in this dataset?',
        overview.numeric_columns?.[0]
          ? `What is the summary (mean, median, min, max) of ${overview.numeric_columns[0]}?`
          : null,
        overview.categorical_columns?.[0]
          ? `What are the top categories in ${overview.categorical_columns[0]}?`
          : null,
        overview.categorical_columns?.[0] && overview.numeric_columns?.[0]
          ? `Plot a bar chart of total ${overview.numeric_columns[0]} by ${overview.categorical_columns[0]}`
          : null,
        overview.numeric_columns?.[0]
          ? `Show a histogram of ${overview.numeric_columns[0]}`
          : null,
      ].filter(Boolean)
    : [];

  const displayError = localError || error;

  return (
    <section className="panel chat-panel" aria-label="Dataset analysis chat">
      <div className="panel-header chat-panel-header">
        <div className="chat-header-title">
          <h2>Ask DataInsight AI</h2>
        </div>
        <div className="chat-header-actions">
          <span
            className={`status-dot ${
              sessionId ? 'status-dot--ready' : 'status-dot--idle'
            }`}
          >
            <span className="status-indicator" aria-hidden="true" />
            {sessionId ? 'Dataset Ready' : 'Upload Required'}
          </span>
          {onClose && (
            <button
              type="button"
              className="btn btn--secondary btn--sm modal-close-btn"
              onClick={onClose}
              aria-label="Close AI Chat"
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
            </button>
          )}
        </div>
      </div>

      <div className="chat-history" role="log" aria-live="polite">
        {!sessionId ? (
          <div className="chat-empty">
            <div className="chat-empty-icon" aria-hidden="true">
              <svg
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
                <path d="M8 10h8" />
                <path d="M8 14h5" />
              </svg>
            </div>
            <p className="chat-empty-title">
              Upload a CSV or XLSX dataset to start analyzing.
            </p>
            <p className="chat-empty-subtitle">
              All numerical answers are computed by deterministic Pandas tools — never invented by the model.
            </p>
          </div>
        ) : messages.length === 0 ? (
          <div className="chat-empty chat-empty--ready">
            <div className="chat-empty-icon chat-empty-icon--ready" aria-hidden="true">
              <svg
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
              </svg>
            </div>
            <p className="chat-empty-title">
              Dataset loaded. Ask a question or pick a prompt below.
            </p>
            <p className="chat-empty-subtitle">
              Every statistic and chart is generated directly from your uploaded data.
            </p>
            {samplePrompts.length > 0 && (
              <div className="sample-prompts">
                {samplePrompts.map((promptText, idx) => (
                  <button
                    key={idx}
                    type="button"
                    className="sample-card"
                    onClick={() => handleSelectPrompt(promptText)}
                    disabled={isSending}
                  >
                    <span className="sample-card-text">{promptText}</span>
                    <svg
                      width="15"
                      height="15"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      className="sample-card-arrow"
                      aria-hidden="true"
                    >
                      <line x1="5" y1="12" x2="19" y2="12" />
                      <polyline points="12 5 19 12 12 19" />
                    </svg>
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          messages.map((msg) => {
            const isCopied = copiedId === msg.id;
            return (
              <article
                key={msg.id}
                className={`message message--${msg.role}`}
                aria-label={
                  msg.role === 'user' ? 'Your question' : 'Assistant answer'
                }
              >
                <div className="message-header">
                  <div className="message-role">
                    {msg.role === 'assistant' && (
                      <span className="ai-avatar" aria-hidden="true">
                        AI
                      </span>
                    )}
                    <span>{msg.role === 'user' ? 'You' : 'DataInsight AI'}</span>
                  </div>

                  {msg.role === 'assistant' && msg.content && (
                    <button
                      type="button"
                      className={`copy-btn ${isCopied ? 'copy-btn--copied' : ''}`}
                      onClick={() => handleCopyAnswer(msg.id, msg.content)}
                      aria-label="Copy assistant answer"
                    >
                      {isCopied ? (
                        <>
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2.4"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            aria-hidden="true"
                          >
                            <polyline points="20 6 9 17 4 12" />
                          </svg>
                          <span>Copied!</span>
                        </>
                      ) : (
                        <>
                          <svg
                            width="13"
                            height="13"
                            viewBox="0 0 24 24"
                            fill="none"
                            stroke="currentColor"
                            strokeWidth="2"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            aria-hidden="true"
                          >
                            <rect x="9" y="9" width="13" height="13" rx="2" />
                            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
                          </svg>
                          <span>Copy</span>
                        </>
                      )}
                    </button>
                  )}
                </div>

                {/* Strictly render text as plain text (no raw HTML injection). */}
                <div className="message-body">{msg.content}</div>

                {msg.role === 'assistant' &&
                  Array.isArray(msg.charts) &&
                  msg.charts.length > 0 && (
                    <div className="message-charts">
                      {msg.charts.map((chart, idx) => (
                        <PlotlyChart key={idx} chart={chart} />
                      ))}
                    </div>
                  )}

                {msg.role === 'assistant' &&
                  Array.isArray(msg.toolSummary) &&
                  msg.toolSummary.length > 0 && (
                    <div className="tool-summary" aria-label="Tools used">
                      {msg.toolSummary.map((item, idx) => (
                        <span
                          key={idx}
                          className={`tool-pill ${
                            item.status === 'ok'
                              ? 'tool-pill--ok'
                              : 'tool-pill--error'
                          }`}
                        >
                          {item.tool} ({item.status})
                        </span>
                      ))}
                    </div>
                  )}
              </article>
            );
          })
        )}

        {isSending && (
          <div
            className="message message--assistant message--loading"
            role="status"
          >
            <div className="message-header">
              <div className="message-role">
                <span className="ai-avatar" aria-hidden="true">
                  AI
                </span>
                <span>DataInsight AI</span>
              </div>
            </div>
            <div className="message-body analyzing-row">
              <span className="analyzing-dots" aria-hidden="true">
                <span />
                <span />
                <span />
              </span>
              <span>Running deterministic analysis tools...</span>
            </div>
          </div>
        )}
        <div ref={messagesEndRef} />
      </div>

      {displayError && (
        <div className="alert alert--error" role="alert">
          <strong>Error:</strong> {displayError}
        </div>
      )}

      <form className="chat-form" onSubmit={handleSubmit}>
        <label htmlFor="chat-question-input" className="sr-only">
          Ask a question about the dataset
        </label>
        <input
          ref={inputRef}
          id="chat-question-input"
          type="text"
          className="chat-input"
          value={question}
          onChange={(e) => {
            setQuestion(e.target.value);
            if (localError) setLocalError('');
          }}
          placeholder={
            sessionId
              ? 'Ask a question about your dataset (e.g., average revenue by region)...'
              : 'Upload a CSV or XLSX dataset first to enable chat'
          }
          disabled={isDisabled}
          maxLength={MAX_QUESTION_LENGTH}
          autoComplete="off"
        />
        {isSending ? (
          <button
            type="button"
            className="btn btn--secondary chat-pause-btn"
            onClick={onPause}
            aria-label="Pause AI response"
          >
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="currentColor"
              aria-hidden="true"
            >
              <rect x="6" y="4" width="4" height="16" rx="1" />
              <rect x="14" y="4" width="4" height="16" rx="1" />
            </svg>
            <span>Pause</span>
          </button>
        ) : (
          <button
            type="submit"
            className="btn btn--primary chat-send-btn"
            disabled={isDisabled || !question.trim()}
          >
            <span>Send</span>
            <svg
              width="15"
              height="15"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.1"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <line x1="22" y1="2" x2="11" y2="13" />
              <polygon points="22 2 15 22 11 13 2 9 22 2" />
            </svg>
          </button>
        )}
      </form>
    </section>
  );
}
