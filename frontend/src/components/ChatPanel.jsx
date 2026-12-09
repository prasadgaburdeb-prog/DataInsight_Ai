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
}) {
  const [question, setQuestion] = useState('');
  const [localError, setLocalError] = useState('');
  const messagesEndRef = useRef(null);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages, isSending]);

  const isDisabled = !sessionId || isSending;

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
      <div className="panel-header">
        <h2>Ask DataInsight AI</h2>
        <span className={`status-dot ${sessionId ? 'status-dot--ready' : 'status-dot--idle'}`}>
          {sessionId ? 'Dataset Ready' : 'Upload Required'}
        </span>
      </div>

      <div className="chat-history" role="log" aria-live="polite">
        {!sessionId ? (
          <div className="chat-empty">
            <p className="chat-empty-title">Upload a CSV or XLSX dataset to start analyzing.</p>
            <p className="chat-empty-subtitle">
              All numerical answers are computed by deterministic Pandas tools — never invented by the model.
            </p>
          </div>
        ) : messages.length === 0 ? (
          <div className="chat-empty">
            <p className="chat-empty-title">Dataset loaded. Ask a question below.</p>
            {samplePrompts.length > 0 && (
              <div className="sample-prompts">
                {samplePrompts.map((promptText, idx) => (
                  <button
                    key={idx}
                    type="button"
                    className="sample-chip"
                    onClick={() => setQuestion(promptText)}
                    disabled={isSending}
                  >
                    {promptText}
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          messages.map((msg) => (
            <article
              key={msg.id}
              className={`message message--${msg.role}`}
              aria-label={msg.role === 'user' ? 'Your question' : 'Assistant answer'}
            >
              <div className="message-role">
                {msg.role === 'user' ? 'You' : 'DataInsight AI'}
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
                          item.status === 'ok' ? 'tool-pill--ok' : 'tool-pill--error'
                        }`}
                      >
                        {item.tool} ({item.status})
                      </span>
                    ))}
                  </div>
                )}
            </article>
          ))
        )}

        {isSending && (
          <div className="message message--assistant message--loading" role="status">
            <div className="message-role">DataInsight AI</div>
            <div className="message-body">Running deterministic analysis tools...</div>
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
        <button
          type="submit"
          className="btn btn--primary"
          disabled={isDisabled || !question.trim()}
        >
          {isSending ? 'Analyzing...' : 'Send'}
        </button>
      </form>
    </section>
  );
}
